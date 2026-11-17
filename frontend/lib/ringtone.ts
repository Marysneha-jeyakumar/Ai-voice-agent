// A soft ringing sound for the seconds before the assistant answers, made in the browser with the
// Web Audio API: no audio file and no extra package. The decisions (when to ring, when to give up)
// are plain functions so they can be tested.

/** How long to wait for the assistant to join before ending the call with a message. */
export const WAIT_LIMIT_SECONDS = 25;
/** One ring pattern repeats every 3 seconds: two short bursts, then a pause. */
export const RING_PERIOD_SECONDS = 3;
const RING_GAIN = 0.05; // quiet

export const RING_BURSTS = [
  { start: 0, duration: 0.4 },
  { start: 0.6, duration: 0.4 },
] as const;

/** The assistant is "there" once it reports any of these states. */
export function assistantJoined(agentState: string): boolean {
  return agentState === "idle" || agentState === "listening" || agentState === "thinking" || agentState === "speaking";
}

/** Ring only while waiting for the assistant, and only if the caller has not switched it off. */
export function shouldRing(options: { agentState: string; enabled: boolean; waitedSeconds: number }): boolean {
  return options.enabled && !assistantJoined(options.agentState) && options.waitedSeconds < WAIT_LIMIT_SECONDS;
}

/**
 * What a caller is told when the assistant never joins. Customers get a plain, friendly sentence;
 * the troubleshooting hint is added only on a development machine (the server decides that).
 */
export function assistantUnavailableMessage(showTechnicalHints: boolean): string {
  const simple = "The AI assistant is temporarily unavailable. Please try again in a few minutes.";
  if (!showTechnicalHints) return simple;
  return `${simple} (Developer hint: the voice agent is probably not running. Start it with "cd agent && uv run python src/agent.py start", wait for "registered worker", and check that the LiveKit settings in frontend/.env.local match agent/.env.local.)`;
}

/** True when it is time to give up waiting for the assistant. */
export function waitExpired(agentState: string, waitedSeconds: number): boolean {
  return !assistantJoined(agentState) && waitedSeconds >= WAIT_LIMIT_SECONDS;
}

export interface Ringtone {
  start(): void;
  stop(): void;
}

/** Call start() from something the caller did (the Start call click came first), then stop(). */
export function createRingtone(): Ringtone {
  let context: AudioContext | null = null;
  let timer: ReturnType<typeof setInterval> | null = null;

  const burst = (ctx: AudioContext, at: number, duration: number) => {
    const gain = ctx.createGain();
    gain.gain.setValueAtTime(0, at);
    gain.gain.linearRampToValueAtTime(RING_GAIN, at + 0.03);
    gain.gain.setValueAtTime(RING_GAIN, at + duration - 0.05);
    gain.gain.linearRampToValueAtTime(0, at + duration);
    gain.connect(ctx.destination);
    for (const frequency of [440, 480]) {
      const tone = ctx.createOscillator();
      tone.frequency.value = frequency;
      tone.connect(gain);
      tone.start(at);
      tone.stop(at + duration);
    }
  };

  const cycle = () => {
    const ctx = context;
    if (!ctx) return;
    for (const item of RING_BURSTS) burst(ctx, ctx.currentTime + item.start, item.duration);
  };

  return {
    start() {
      if (timer) return;
      const Constructor: typeof AudioContext | undefined =
        (globalThis as { AudioContext?: typeof AudioContext }).AudioContext ??
        (globalThis as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!Constructor) return; // no sound support: the on-screen status still shows
      try {
        context = new Constructor();
        void context.resume();
        cycle();
        timer = setInterval(cycle, RING_PERIOD_SECONDS * 1000);
      } catch {
        this.stop();
      }
    },
    stop() {
      if (timer) clearInterval(timer);
      timer = null;
      const ctx = context;
      context = null;
      if (ctx) void ctx.close().catch(() => undefined);
    },
  };
}
