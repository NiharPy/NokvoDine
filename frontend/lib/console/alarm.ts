"use client";

/**
 * The sound a kitchen actually hears.
 *
 * ⚠️ SYNTHESISED, NOT AN AUDIO FILE. A kitchen tablet is on a patchy wifi
 * behind a fryer; an `<audio src>` that fails to fetch is an alarm that does
 * not sound, and it fails silently by definition. Two oscillators and a gain
 * envelope need no network, no asset pipeline, and no cache.
 *
 * ⚠️ AND IT REPEATS UNTIL SOMEBODY ACKNOWLEDGES IT. A single chime is missed
 * over an extractor fan — the whole reason this exists is that an order can sit
 * unseen, and a notification nobody heard is indistinguishable from one that
 * was never sent.
 */

/** Gap between chimes. Long enough not to be maddening, short enough that
 *  somebody crossing a kitchen hears it more than once. */
const REPEAT_MS = 4_000;

/** Two tones a fifth apart, the shape of a doorbell — it reads as "somebody is
 *  here" rather than as an error, which is what a new order is. */
const NOTES = [880, 1318.5];

type State = {
  context: AudioContext | null;
  timer: ReturnType<typeof setInterval> | null;
};

const state: State = { context: null, timer: null };

function ctor(): typeof AudioContext | undefined {
  if (typeof window === "undefined") return undefined;
  return (
    window.AudioContext ??
    (window as unknown as { webkitAudioContext?: typeof AudioContext })
      .webkitAudioContext
  );
}

export function supported(): boolean {
  return ctor() !== undefined;
}

/**
 * Whether the browser will actually let us make a noise.
 *
 * ⚠️ AUTOPLAY IS BLOCKED UNTIL A USER GESTURE, AND A KITCHEN CONSOLE IS LEFT
 * OPEN ON A COUNTER. A tablet that has been showing this page since breakfast
 * has had no gesture for hours, so an alarm that assumes it can just play is an
 * alarm that is silently muted exactly when it is needed. The caller shows a
 * button when this is false; tapping it both unlocks the context and proves a
 * human is there.
 */
export function unlocked(): boolean {
  return state.context !== null && state.context.state === "running";
}

/** How long to wait on `resume()` before deciding it is not going to happen.
 *  A gesture-backed resume is effectively instant; this only ever bounds the
 *  case that would otherwise hang. */
const RESUME_TIMEOUT_MS = 400;

export async function unlock(): Promise<boolean> {
  const Ctor = ctor();
  if (!Ctor) return false;
  try {
    state.context ??= new Ctor();
    if (state.context.state === "running") return true;

    // ⚠️ `resume()` DOES NOT REJECT WHEN AUTOPLAY IS BLOCKED — IT NEVER
    // SETTLES. Verified in Chrome: a context created without a user gesture
    // stays `suspended` and the promise sits pending indefinitely. Awaiting it
    // bare means the caller's `.then` never runs, so the "Turn on sound"
    // button never appears, and the alarm is mute with no affordance and no
    // error — the precise shape of silent failure this whole feature exists to
    // end. Race it, then ask the context what actually happened rather than
    // trusting the promise to tell us.
    await Promise.race([
      state.context.resume().catch(() => undefined),
      new Promise((resolve) => setTimeout(resolve, RESUME_TIMEOUT_MS)),
    ]);
    // ⚠️ RE-READ, AND THE CAST IS WHY. TypeScript narrowed `state` to "not
    // running" at the early return above and has no way to know that
    // `resume()` mutates it — the whole point of the call. Widening the read
    // says that plainly; comparing the narrowed type would be a compile error
    // about a value that genuinely changed underneath it.
    return (state.context.state as AudioContextState) === "running";
  } catch {
    return false;
  }
}

function chime(): void {
  const context = state.context;
  if (!context || context.state !== "running") return;

  NOTES.forEach((frequency, index) => {
    const at = context.currentTime + index * 0.18;
    const osc = context.createOscillator();
    const gain = context.createGain();

    // A triangle rather than a sine: more harmonics, so it carries over
    // extraction and clatter without being shrill.
    osc.type = "triangle";
    osc.frequency.setValueAtTime(frequency, at);

    // An envelope, not a square on/off — a hard edge clicks, and a click is
    // what a broken speaker sounds like.
    gain.gain.setValueAtTime(0.0001, at);
    gain.gain.exponentialRampToValueAtTime(0.35, at + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.42);

    osc.connect(gain);
    gain.connect(context.destination);
    osc.start(at);
    osc.stop(at + 0.45);
  });
}

/** Start sounding, and keep sounding. Calling it twice does not double it. */
export function start(): void {
  if (state.timer !== null) return;
  chime();
  state.timer = setInterval(chime, REPEAT_MS);
}

export function stop(): void {
  if (state.timer !== null) {
    clearInterval(state.timer);
    state.timer = null;
  }
}

export function sounding(): boolean {
  return state.timer !== null;
}
